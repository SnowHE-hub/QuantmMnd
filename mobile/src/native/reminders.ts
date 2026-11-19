import { Capacitor, registerPlugin } from '@capacitor/core'
import { minutesToHm, type ReminderSettings } from '../app/reminders'

// 本地提醒的原生薄层（QmAlarmPlugin.java）在网页一侧的接口。
// 测试和桌面浏览器里用内存实现顶替；没有原生薄层的环境里 available 为假，设置页写明"这里没有本地提醒"。

export interface ReminderStatus extends ReminderSettings {
  /** 系统允不允许这个应用发通知 */
  notificationsAllowed: boolean
  /** 上次同步到当天数据的时刻（手机的钟，毫秒）；从来没有是 0 */
  lastFreshMs: number
}

export interface Reminders {
  available: boolean
  /** dates、followups 不给就保留原生一侧已有的名单。followups 是补提醒的日子（D15），每项 "日子:应到日" */
  configure(s: ReminderSettings, dates?: string[], followups?: string[]): Promise<ReminderStatus>
  noteFresh(): Promise<void>
  /** C11：今天在本地数出来的待决定条数。0 条到点就不提醒 */
  notePending(n: number): Promise<void>
  status(): Promise<ReminderStatus>
  requestPermission(): Promise<ReminderStatus>
  /** 取消闹钟并清掉设置 */
  clear(): Promise<void>
}

interface Raw {
  enabled: boolean
  reminderMinute: number
  deadmanMinute: number
  notificationsAllowed: boolean
  lastFreshMs: number
}

interface QmAlarmPlugin {
  configure(o: { enabled: boolean; reminder: string | null; deadman: string | null; dates?: string[]; followups?: string[] }): Promise<Raw>
  noteFresh(): Promise<void>
  notePending(o: { n: number }): Promise<void>
  status(): Promise<Raw>
  requestPermission(): Promise<Raw>
  clear(): Promise<void>
}

const QmAlarm = registerPlugin<QmAlarmPlugin>('QmAlarm')

function fromRaw(r: Raw): ReminderStatus {
  return { enabled: r.enabled === true, reminder: minutesToHm(r.reminderMinute), deadman: minutesToHm(r.deadmanMinute), notificationsAllowed: r.notificationsAllowed === true, lastFreshMs: Number(r.lastFreshMs) || 0 }
}

export const nativeReminders: Reminders = {
  available: Capacitor.isNativePlatform(),
  configure: async (s, dates, followups) =>
    fromRaw(await QmAlarm.configure({ enabled: s.enabled, reminder: s.reminder, deadman: s.deadman, ...(dates ? { dates } : {}), ...(followups ? { followups } : {}) })),
  noteFresh: () => QmAlarm.noteFresh(),
  notePending: (k) => QmAlarm.notePending({ n: k }),
  status: async () => fromRaw(await QmAlarm.status()),
  requestPermission: async () => fromRaw(await QmAlarm.requestPermission()),
  clear: () => QmAlarm.clear(),
}

const OFF: ReminderStatus = { enabled: false, reminder: null, deadman: null, notificationsAllowed: false, lastFreshMs: 0 }

/** 没有原生薄层的环境 */
export const noReminders: Reminders = {
  available: false,
  configure: async () => OFF,
  noteFresh: async () => undefined,
  notePending: async () => undefined,
  status: async () => OFF,
  requestPermission: async () => OFF,
  clear: async () => undefined,
}

/** 测试用的内存实现：记下收到的每一次调用 */
export function memoryReminders(now: () => number = () => Date.now(), allowed = false) {
  let st: ReminderStatus = { ...OFF, notificationsAllowed: allowed }
  const calls: { op: string; arg?: unknown }[] = []
  let dates: string[] = []
  let followups: string[] = []
  const r: Reminders & { calls: typeof calls; dates: () => string[]; followups: () => string[]; allow: (v: boolean) => void } = {
    available: true,
    calls,
    dates: () => dates,
    followups: () => followups,
    allow: (v) => {
      allowed = v
    },
    configure: async (s, d, f) => {
      calls.push({ op: 'configure', arg: { ...s, dates: d, ...(f ? { followups: f } : {}) } })
      st = { ...st, ...s }
      if (d) dates = d
      if (f) followups = f
      return st
    },
    noteFresh: async () => {
      calls.push({ op: 'noteFresh' })
      st = { ...st, lastFreshMs: now() }
    },
    notePending: async (k) => {
      calls.push({ op: 'notePending', arg: k })
    },
    status: async () => st,
    requestPermission: async () => {
      calls.push({ op: 'requestPermission' })
      st = { ...st, notificationsAllowed: allowed }
      return st
    },
    clear: async () => {
      calls.push({ op: 'clear' })
      st = { ...OFF, notificationsAllowed: st.notificationsAllowed }
      dates = []
      followups = []
    },
  }
  return r
}
