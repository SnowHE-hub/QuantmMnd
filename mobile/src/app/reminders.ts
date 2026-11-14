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
 * 手机上没有日历时返回空名单，原生一侧按"每天都提醒"处理。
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
