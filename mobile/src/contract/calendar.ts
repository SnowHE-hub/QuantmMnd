import type { DueRule, TradingCalendar } from './types'

// 手机自己算"现在应有哪个数据日"，以及"现在算不算过期"。口径与后端一致：
//   应到日（timing.py 的 latest_closed）：北京时间 15:00 收盘之后，当天才算已经收盘。
//   应到时刻（judge/calendar.json 的 due_rule）：某个交易日的数据应在悉尼次日 07:30 前到齐。
//   过期（网关 sync/latest 的 overdue）：数据日落后于应到日，并且要么已经过了应到时刻，
//   要么落后不止一个交易日。
// 只按收盘算是不够的：收盘后到次日早上之间，当天的数据本来就还没到，这段时间不算过期。
// 这样家里电脑关着的时候，手机也知道手上的快照是不是过期了。

const CLOSE_MINUTES = 15 * 60

/** 快照里没有 due_rule 时用的缺省规则，与后端的常量相同 */
export const DEFAULT_DUE_RULE: DueRule = { tz: 'Australia/Sydney', time: '07:30', day_offset: 1, text: null }

function beijing(now: Date): { date: string; minutes: number } {
  // 北京时间没有夏令时，固定 UTC+8。
  const t = new Date(now.getTime() + 8 * 3600 * 1000)
  return { date: t.toISOString().slice(0, 10), minutes: t.getUTCHours() * 60 + t.getUTCMinutes() }
}

/** now 时已经收盘的最近一个交易日；日历里找不到返回 null */
export function latestClosed(days: readonly string[], now: Date): string | null {
  const { date, minutes } = beijing(now)
  let i = -1
  for (let k = days.length - 1; k >= 0; k--) {
    if (days[k] <= date) {
      i = k
      break
    }
  }
  if (i >= 0 && days[i] === date && minutes < CLOSE_MINUTES) i -= 1
  return i >= 0 ? days[i] : null
}

/** 某个时区里的墙上时刻对应的绝对时刻。时区有夏令时，所以用系统的时区数据算偏移。 */
export function zonedTime(dateStr: string, hhmm: string, tz: string): Date | null {
  const dm = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr)
  const tm = /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(hhmm)
  if (!dm || !tm) return null
  const wall = Date.UTC(+dm[1], +dm[2] - 1, +dm[3], +tm[1], +tm[2], tm[3] ? +tm[3] : 0)
  let f: Intl.DateTimeFormat
  try {
    f = new Intl.DateTimeFormat('en-GB', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
  } catch {
    return null
  }
  const offsetAt = (t: number): number => {
    const o: Record<string, number> = {}
    for (const p of f.formatToParts(new Date(t))) if (p.type !== 'literal') o[p.type] = Number(p.value)
    return Date.UTC(o.year, o.month - 1, o.day, o.hour, o.minute, o.second) - t
  }
  // 先按"墙上时刻当作 UTC"估一个偏移，再用得到的时刻修正一次；跨夏令时切换点也成立。
  let t = wall - offsetAt(wall)
  t = wall - offsetAt(t)
  return new Date(t)
}

/** 数据日为 expected 的那份数据应到的时刻 */
export function dueAt(expected: string, rule: DueRule): Date | null {
  const d = new Date(`${expected}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return null
  d.setUTCDate(d.getUTCDate() + rule.day_offset)
  return zonedTime(d.toISOString().slice(0, 10), rule.time, rule.tz)
}

export type PhoneExpected =
  | {
      ok: true
      /** 现在已经收盘的最近一个交易日 */
      expected: string
      now: Date
      rule: DueRule
      days: readonly string[]
    }
  | { ok: false; reason: string }

/** 判断不了的时候不猜：日历缺失、过期、或手机日期早于日历起点，都如实返回原因 */
export function phoneExpected(cal: TradingCalendar | null, now: Date): PhoneExpected {
  if (cal === null || cal.days.length === 0) {
    return { ok: false, reason: '手机上没有交易日历，判断不了内容是不是过期了' }
  }
  if (cal.days[cal.days.length - 1] !== cal.through) {
    return { ok: false, reason: '手机上的交易日历前后对不上，判断不了内容是不是过期了' }
  }
  const { date } = beijing(now)
  if (date > cal.through) {
    return { ok: false, reason: `手机上的交易日历只到 ${cal.through}，判断不了内容是不是过期了` }
  }
  const d = latestClosed(cal.days, now)
  if (d === null) {
    return { ok: false, reason: '手机的日期早于交易日历的起点，手机时间可能不对' }
  }
  const rule = cal.due_rule ?? DEFAULT_DUE_RULE
  if (dueAt(d, rule) === null) {
    return { ok: false, reason: '交易日历里的应到时刻规则读不懂，判断不了内容是不是过期了' }
  }
  return { ok: true, expected: d, now, rule, days: cal.days }
}

export interface Lag {
  /** 数据日是否落后于应到日 */
  behind: boolean
  /** 落后几个交易日 */
  gap: number
  /** 应到日那份数据应到的时刻 */
  dueAt: Date
  /** 过期 = 落后，并且要么已经过了应到时刻，要么落后不止一个交易日 */
  overdue: boolean
}

/** 数据日 asOf 相对应到日 expected 的落后情况。口径同网关的 sync/latest */
export function lagOf(asOf: string, expected: string, p: Extract<PhoneExpected, { ok: true }>): Lag {
  const behind = asOf < expected
  const gap = p.days.filter((x) => x > asOf && x <= expected).length
  const due = dueAt(expected, p.rule) as Date
  return { behind, gap, dueAt: due, overdue: behind && (p.now.getTime() >= due.getTime() || gap >= 2) }
}
