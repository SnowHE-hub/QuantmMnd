// 示例场景。全部是编的，见 build.ts 顶部的说明。
import type { SyncState } from '../contract/types'
import { EMPTY_BUNDLE, type Bundle } from '../data/snapshot'
import { makeBundle, patchFile, withFile, type PersonalCard } from './build'

export interface Scenario {
  id: string
  label: string
  bundle: Bundle
  /** 示例时钟。示例数据的日期是编的，所以配一个固定的"现在" */
  now: string
  sync: SyncState
}

const online = (at: string): SyncState => ({ online: true, last_sync_at: at })

const JIA: PersonalCard = {
  item_id: 'pv:3fa9c1d2e4b5a6f7:r01',
  ref: '3fa9c1d2e4b5a6f7',
  ticker: '600xxx',
  name: '示例甲',
  action: '建议卖出 50%',
  rationale: '触发：R2 连续 2 日收盘低于 MA20',
  evidence: 3,
  can: true,
  reason: null,
}

const YI_PAST: PersonalCard = {
  item_id: 'pv:81c2aa04d9e3b7f0:r02',
  ref: '81c2aa04d9e3b7f0',
  ticker: '300xxx',
  name: '示例乙',
  action: '建议卖出 50%',
  rationale: '触发：分批止盈第一档',
  evidence: 2,
  can: false,
  reason: '已过记录截止（11-23 北京 15:00）。现在记录会标为 late，不进主指标。',
}

const BING_OPEN: PersonalCard = {
  item_id: 'pv:81c2aa04d9e3b7f0:r03',
  ref: '81c2aa04d9e3b7f0',
  ticker: '002xxx',
  name: '示例丙',
  action: null,
  rationale: null,
  evidence: 0,
  can: true,
  reason: null,
}

// 决策日 11-25（周三），下一交易日 11-26。产物北京 02:12 到齐（悉尼 05:12）。
const OK = makeBundle({ D: '2026-11-25', gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00', personal: [JIA] })
const P = '2026-11-25'

// 决策日 11-19（周四）：不是调仓日，大脑标记没有冻结，没有个人卡。
const EMPTY = makeBundle({ D: '2026-11-19', gen: '2026-11-20T03:31:10+08:00', updatedAt: '2026-11-20T01:47:00+08:00', paper: 'none', brain: 'unfrozen' })

// 产物离结果可见只差几分钟才到。
const LATE = makeBundle({ D: '2026-11-25', gen: '2026-11-26T09:21:30+08:00', updatedAt: '2026-11-26T09:19:00+08:00' })

// 导出任务自己就标了陈旧：数据日 11-20（周五），应到 11-23（周一）。卡片已过记录截止。
const STALE = makeBundle({
  D: '2026-11-20',
  E: '2026-11-23',
  gen: '2026-11-24T04:10:00+08:00',
  updatedAt: '2026-11-21T02:12:00+08:00',
  paper: 'none',
  personal: [YI_PAST],
  productionFailed: true,
})

const FAILED = makeBundle({ D: '2026-11-23', gen: '2026-11-24T04:10:00+08:00', updatedAt: '2026-11-24T04:00:00+08:00', status: 'failed', personal: [JIA] })
const UNKNOWN = makeBundle({ D: '2026-11-23', gen: '2026-11-24T02:40:00+08:00', updatedAt: '2026-11-24T02:40:00+08:00', status: 'unknown' })

export const SCENARIOS: Scenario[] = [
  { id: 'ok', label: '正常', bundle: OK, now: '2026-11-26T06:13:00+08:00', sync: online('2026-11-26T04:12:00+08:00') },
  { id: 'empty', label: '空', bundle: EMPTY, now: '2026-11-20T04:45:00+08:00', sync: online('2026-11-20T04:12:00+08:00') },
  { id: 'late', label: '产物晚到', bundle: LATE, now: '2026-11-26T09:22:00+08:00', sync: online('2026-11-26T09:21:40+08:00') },
  { id: 'after', label: '已过结果可见', bundle: OK, now: '2026-11-26T09:40:00+08:00', sync: online('2026-11-26T04:12:00+08:00') },
  { id: 'stale', label: '陈旧（电脑标的）', bundle: STALE, now: '2026-11-24T05:30:00+08:00', sync: online('2026-11-24T05:29:00+08:00') },
  // 快照自己两个日期相等，但已经是好几天前的：电脑关机的情形。靠手机时钟和日历判出来。
  { id: 'expired', label: '陈旧（电脑关机）', bundle: OK, now: '2026-12-01T10:00:00+08:00', sync: { online: false, last_sync_at: '2026-11-26T04:12:00+08:00' } },
  { id: 'failed', label: '失败', bundle: FAILED, now: '2026-11-24T05:30:00+08:00', sync: online('2026-11-24T05:29:00+08:00') },
  { id: 'missing', label: '缺失', bundle: withFile(OK, `${P}/judge/status.json`, null), now: '2026-11-26T06:13:00+08:00', sync: online('2026-11-26T04:12:00+08:00') },
  { id: 'unknown', label: '未知', bundle: UNKNOWN, now: '2026-11-24T02:41:00+08:00', sync: online('2026-11-24T02:40:30+08:00') },
  { id: 'offline', label: '机器离线', bundle: OK, now: '2026-11-26T06:13:00+08:00', sync: { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' } },
  { id: 'never', label: '从未同步', bundle: EMPTY_BUNDLE, now: '2026-11-24T05:30:00+08:00', sync: { online: false, last_sync_at: null } },
  {
    id: 'nodate',
    label: '没写日期',
    bundle: patchFile(OK, `${P}/judge/status.json`, (d) => {
      d.expected_as_of = null
    }),
    now: '2026-11-26T06:13:00+08:00',
    sync: online('2026-11-26T04:12:00+08:00'),
  },
  { id: 'nocal', label: '没有日历', bundle: withFile(OK, `${P}/judge/calendar.json`, null), now: '2026-11-26T06:13:00+08:00', sync: online('2026-11-26T04:12:00+08:00') },
  {
    id: 'inner',
    label: '内层缺字段',
    bundle: patchFile(OK, `${P}/judge/status.json`, (d) => {
      d.data = {}
    }),
    now: '2026-11-26T06:13:00+08:00',
    sync: online('2026-11-26T04:12:00+08:00'),
  },
  {
    id: 'usersbad',
    label: '个人层缺字段',
    bundle: patchFile(OK, `${P}/users/u01/today.json`, (d) => {
      const items = (d.data as { items: Record<string, Record<string, unknown>> }).items
      for (const k of Object.keys(items)) delete items[k].recordable
    }),
    now: '2026-11-26T06:13:00+08:00',
    sync: online('2026-11-26T04:12:00+08:00'),
  },
  { id: 'broken', label: '坏响应', bundle: withFile(OK, `${P}/judge/status.json`, '{"status":"fine","data":{}}'), now: '2026-11-26T06:13:00+08:00', sync: online('2026-11-26T04:12:00+08:00') },
]

export function scenarioById(id: string): Scenario {
  return SCENARIOS.find((s) => s.id === id) ?? SCENARIOS[0]
}

export const EXAMPLE = { OK, EMPTY, LATE, STALE, FAILED, UNKNOWN, JIA, YI_PAST, BING_OPEN }
