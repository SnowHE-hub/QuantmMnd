import { DEFAULT_DUE_RULE, lagOf, phoneExpected } from '../contract/calendar'
import type { TradingCalendar } from '../contract/types'
import { vCalendar } from '../contract/validate'
import { readDoc, readLatest, type Bundle } from '../data/snapshot'

// 本地提醒和死人开关在网页一侧的部分：设置的写法、给原生薄层的日期名单、"今天的数据到了没有"的判断。
// 到点发通知的是原生的闹钟接收器（QmAlarmReceiver.java），那时进程可能已经被杀掉，这里的代码不在场。
// 所以通知只发固定文案（主控裁决 D2），实际情况等打开应用之后在今日页和系统健康页核实。

export interface ReminderSettings {
  enabled: boolean
  /** 手机本地时间的钟点 "HH:MM"；空表示不设 */
  reminder: string | null
  /** 死人开关的钟点：到这个时刻今天还没有同步到当天的数据，就提示系统可能缺席 */
  deadman: string | null
}

/** 缺省钟点按悉尼算：数据应在 07:30 前到齐，所以 07:40 提醒，09:00 还没同步到就算缺席 */
export const DEFAULT_REMINDERS: ReminderSettings = { enabled: false, reminder: '07:40', deadman: '09:00' }

export function validHm(s: string | null | undefined): s is string {
  return typeof s === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(s)
}

export function minutesToHm(m: number): string | null {
  if (!Number.isInteger(m) || m < 0 || m >= 1440) return null
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
}

/** 设置能不能存。死人开关要晚于提醒：先提醒去看，过一阵还没同步到才算缺席 */
export function settingsError(s: ReminderSettings): string | null {
  if (s.reminder !== null && !validHm(s.reminder)) return '提醒时刻要写成 HH:MM，例如 07:40'
  if (s.deadman !== null && !validHm(s.deadman)) return '死人开关时刻要写成 HH:MM，例如 09:00'
  if (s.reminder !== null && s.deadman !== null && s.deadman <= s.reminder) return '死人开关时刻要晚于提醒时刻'
  return null
}

function addDays(date: string, n: number): string {
  const d = new Date(`${date}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

function calendarOf(bundle: Bundle): TradingCalendar | null {
  return readDoc<TradingCalendar>(bundle, 'judge', 'calendar.json', vCalendar)?.env.data ?? null
}

/**
 * 应有数据的日子（应到规则所在时区的日期）：每个交易日的数据在它之后第 day_offset 天早上到。
 * 只给今天前一天起的，最多 n 个。原生薄层按这份名单决定哪天提醒；周末和节假日之后的早上不在名单里。
 * 手机上没有日历时返回空名单（原生一侧对空名单按"每天都提醒"处理，所以空名单不交给原生，见 alarmLists）。
 */
export function dueLocalDates(bundle: Bundle, now: Date, n = 60): string[] {
  const cal = calendarOf(bundle)
  if (cal === null || cal.days.length === 0) return []
  const offset = (cal.due_rule ?? DEFAULT_DUE_RULE).day_offset
  const from = addDays(now.toISOString().slice(0, 10), -2)
  return cal.days
    .map((d) => addDays(d, offset))
    .filter((d) => d >= from)
    .slice(0, n)
}

/**
 * 交给原生薄层的两份名单（Judge 复核客户端 P3 与 D15/D16 的 P3-1）。
 * 应有数据的日子是空的，说明手上没有日历（钟往回拨、缓存过期被清掉又没联网……），判断不了哪天该有数据：
 * 这时两份都不交（undefined），原生保留原来的。交一份空名单过去，原生会按"每天都是应有数据的日子"处理，
 * 周末节假日误报"系统可能缺席"，补提醒的名单也被清空。
 * 应有数据的日子不空就两份都交：补提醒的名单可以合法地是空的（例如应到规则的偏移是 0）。
 * 清空本机走的是 clear，不经过这里。
 */
export function alarmLists(dates: string[], followups: string[] | undefined): { dates: string[] | undefined; followups: string[] | undefined } {
  if (dates.length === 0) return { dates: undefined, followups: undefined }
  return { dates, followups }
}

/**
 * 补提醒的日子（主控裁决补充三 D15）：周五（或节前最后一个交易日）的待决定项，到下一个交易日早上还没决定完，再提醒一次。
 * 也就是隔了周末或节假日之后的第一个交易日 n：n 自己不是任何交易日的应到日（这天早上没有新数据），而它前一个交易日的应到日早于 n。
 * 平常的交易日早上本来就是应到日，不在这里。
 * 每一项写成 "n:应到日"（例如 "2026-11-30:2026-11-28"）：原生一侧到点时要核对"那个应到日当天或之后同步到过数据、数过条数"，
 * 所以把应到日一起带上，不让它去别的名单里找。范围和 dueLocalDates 一样：今天前两天起，最多 n 个。没有日历返回空。
 */
export function followUpLocalDates(bundle: Bundle, now: Date, n = 60): string[] {
  const cal = calendarOf(bundle)
  if (cal === null || cal.days.length === 0) return []
  const offset = (cal.due_rule ?? DEFAULT_DUE_RULE).day_offset
  const from = addDays(now.toISOString().slice(0, 10), -2)
  const dueDays = new Set(cal.days.map((d) => addDays(d, offset)))
  const out: string[] = []
  for (let i = 1; i < cal.days.length && out.length < n; i++) {
    const day = cal.days[i]
    const due = addDays(cal.days[i - 1], offset)
    if (day >= from && due < day && !dueDays.has(day)) out.push(`${day}:${due}`)
  }
  return out
}

/**
 * 手上这份快照是不是已经是应到日的数据（不落后）。只有这时才告诉原生薄层"今天的数据到了"，
 * 死人开关今天就不响。数据落后一天、哪怕还没过应到时刻，也不算到了。判断不了的时候算没到。
 */
export function hasTodaysData(bundle: Bundle, now: Date): boolean {
  const latest = readLatest(bundle)
  if (latest === null) return false
  const p = phoneExpected(calendarOf(bundle), now)
  if (!p.ok) return false
  return !lagOf(latest.data_date, p.expected, p).behind
}
