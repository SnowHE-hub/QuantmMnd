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
  ticker: '605168.SH',
  name: '示例甲',
  action: '建议卖出 50%',
  rationale: '触发：R2 连续 2 日收盘低于 MA20',
  evidence: 3,
  can: true,
  reason: null,
}

const BING: PersonalCard = {
  item_id: 'pv:81c2aa04d9e3b7f0:r03',
  ref: '81c2aa04d9e3b7f0',
  ticker: '688593.SH',
  name: '示例丙',
  action: null,
  rationale: null,
  evidence: 0,
  can: true,
  reason: null,
}

// 决策日 11-25（周三），调仓日，下一交易日 11-26。产物北京 02:12 到齐（悉尼 05:12）。
// 与后端 v1 的快照一样，没有个人持仓卡。
const OK = makeBundle({ D: '2026-11-25', gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00' })
const P = '2026-11-25'

// 同一天，多一张个人持仓卡。后端本阶段不会给出这种快照；只用来验证禁止截图那条线。
const PERSONAL = makeBundle({ D: '2026-11-25', gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00', personal: [JIA] })

// 决策日 11-19（周四）：不是调仓日，大脑标记没有冻结，没有任何待决定项。
const EMPTY = makeBundle({ D: '2026-11-19', gen: '2026-11-20T03:31:10+08:00', updatedAt: '2026-11-20T01:47:00+08:00', paper: 'none', brain: 'unfrozen' })

// 产物离结果可见只差几分钟才到。
const LATE = makeBundle({ D: '2026-11-25', gen: '2026-11-26T09:21:30+08:00', updatedAt: '2026-11-26T09:19:00+08:00' })

// 产物在结果可见之后才到。
const LATE_AFTER = makeBundle({ D: '2026-11-25', gen: '2026-11-26T09:41:00+08:00', updatedAt: '2026-11-26T09:40:00+08:00' })

// 导出任务自己就标了陈旧：数据日 11-20（周五），应到 11-23（周一），那一夜的生产失败了。
// 卡片在快照里已经是不可记录（不是最新的决策日）。
const STALE = makeBundle({ D: '2026-11-20', E: '2026-11-23', gen: '2026-11-24T04:10:00+08:00', updatedAt: '2026-11-21T02:12:00+08:00', productionFailed: true })

const FAILED = makeBundle({ D: '2026-11-23', gen: '2026-11-24T04:10:00+08:00', updatedAt: '2026-11-24T04:00:00+08:00', status: 'failed' })
const UNKNOWN = makeBundle({ D: '2026-11-23', gen: '2026-11-24T02:40:00+08:00', updatedAt: '2026-11-24T02:40:00+08:00', status: 'unknown' })

const MORNING = '2026-11-26T06:13:00+08:00'
const SYNCED = online('2026-11-26T04:12:00+08:00')

export const SCENARIOS: Scenario[] = [
  { id: 'ok', label: '正常', bundle: OK, now: MORNING, sync: SYNCED },
  { id: 'personal', label: '含个人持仓卡', bundle: PERSONAL, now: MORNING, sync: SYNCED },
  // C12：带持仓金额版的场景（金额全是合成的，标"示例"）。别的场景没有金额，今日页仍可截图
  { id: 'amounts', label: '含持仓金额', bundle: OK, now: MORNING, sync: SYNCED },
  // C13：今日页“昨天你做了什么”（合成的持仓行为，名称是“示例××”）
  { id: 'actions', label: '昨天的持仓行为', bundle: OK, now: MORNING, sync: SYNCED },
  // C14：复盘页的第四块（持仓盈亏归因，只给站长）。合成的，组名是示例持仓的"示例××"
  { id: 'review', label: '复盘（含归因示例）', bundle: OK, now: MORNING, sync: SYNCED },
  { id: 'empty', label: '空', bundle: EMPTY, now: '2026-11-20T04:45:00+08:00', sync: online('2026-11-20T04:12:00+08:00') },
  { id: 'late', label: '产物晚到', bundle: LATE, now: '2026-11-26T09:22:00+08:00', sync: online('2026-11-26T09:21:40+08:00') },
  { id: 'after', label: '已过结果可见', bundle: OK, now: '2026-11-26T09:40:00+08:00', sync: SYNCED },
  // 收盘之后、次日早上之前：当天的数据本来就还没到。不算陈旧，只提示一句；卡片已过记录截止。
  { id: 'evening', label: '收盘后数据未到', bundle: OK, now: '2026-11-26T19:00:00+08:00', sync: SYNCED },
  { id: 'stale', label: '陈旧（电脑标的）', bundle: STALE, now: '2026-11-24T05:30:00+08:00', sync: online('2026-11-24T05:29:00+08:00') },
  // 快照自己两个日期相等，但已经是好几天前的：电脑关机的情形。靠手机时钟和日历判出来。
  { id: 'expired', label: '陈旧（电脑关机）', bundle: OK, now: '2026-12-01T10:00:00+08:00', sync: { online: false, last_sync_at: '2026-11-26T04:12:00+08:00' } },
  { id: 'failed', label: '失败', bundle: FAILED, now: '2026-11-24T05:30:00+08:00', sync: online('2026-11-24T05:29:00+08:00') },
  { id: 'missing', label: '缺失', bundle: withFile(OK, `${P}/judge/status.json`, null), now: MORNING, sync: SYNCED },
  { id: 'unknown', label: '未知', bundle: UNKNOWN, now: '2026-11-24T02:41:00+08:00', sync: online('2026-11-24T02:40:30+08:00') },
  { id: 'offline', label: '机器离线', bundle: OK, now: MORNING, sync: { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' } },
  { id: 'never', label: '从未同步', bundle: EMPTY_BUNDLE, now: '2026-11-24T05:30:00+08:00', sync: { online: false, last_sync_at: null } },
  {
    id: 'nodate',
    label: '没写日期',
    bundle: patchFile(OK, `${P}/judge/status.json`, (d) => {
      d.expected_as_of = null
    }),
    now: MORNING,
    sync: SYNCED,
  },
  { id: 'nocal', label: '没有日历', bundle: withFile(OK, `${P}/judge/calendar.json`, null), now: MORNING, sync: SYNCED },
  {
    id: 'inner',
    label: '内层缺字段',
    bundle: patchFile(OK, `${P}/judge/status.json`, (d) => {
      d.data = {}
    }),
    now: MORNING,
    sync: SYNCED,
  },
  {
    id: 'usersbad',
    label: '用户树缺字段',
    bundle: patchFile(OK, `${P}/me/today.json`, (d) => {
      const items = (d.data as { items: Record<string, Record<string, unknown>> }).items
      for (const k of Object.keys(items)) delete items[k].recordable
    }),
    now: MORNING,
    sync: SYNCED,
  },
  { id: 'broken', label: '坏响应', bundle: withFile(OK, `${P}/judge/status.json`, '{"status":"fine","data":{}}'), now: MORNING, sync: SYNCED },
]

export function scenarioById(id: string): Scenario {
  return SCENARIOS.find((s) => s.id === id) ?? SCENARIOS[0]
}

export const EXAMPLE = { OK, PERSONAL, EMPTY, LATE, LATE_AFTER, STALE, FAILED, UNKNOWN, JIA, BING }
